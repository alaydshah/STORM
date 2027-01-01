"""Add cooperative Terminal pause to the isolated guarded-pause experiment image."""

from pathlib import Path
import shutil
import sys

def replace_once(path, old, new):
    # Host staging uses Python 3.10. The agent image validates Python 3.12 files.
    source = path.read_text()
    if source.count(old) != 1:
        raise ValueError(f"{path}: expected one occurrence of {old!r}")
    path.write_text(source.replace(old, new))


def install(stage):
    sdk = stage / "software-agent-sdk"
    sdk_package = sdk / "openhands-sdk/openhands/sdk"
    terminals = sdk / "openhands-tools/openhands/tools/terminal"
    server = sdk / "openhands-agent-server/openhands/agent_server"
    shutil.copyfile(Path(__file__).with_name("paperbench_run_stop.py"),
                    sdk_package / "conversation/paperbench_run_stop.py")

    local = sdk_package / "conversation/impl/local_conversation.py"
    replace_once(local, "                with self._state:\n                    # Pause attempts",
                 """                with self._state:
                    control = getattr(self, "paperbench_run_stop", None)
                    if control is not None and control.requested.is_set():
                        if self._state.execution_status == ConversationExecutionStatus.RUNNING:
                            self._state.execution_status = ConversationExecutionStatus.PAUSED
                            self._on_event(PauseEvent())
                        break
                    # Pause attempts""")

    service = server / "event_service.py"
    replace_once(service, "from openhands.sdk.utils.async_utils import AsyncCallbackWrapper",
                 "from openhands.sdk.utils.async_utils import AsyncCallbackWrapper\n"
                 "from openhands.sdk.conversation.paperbench_run_stop import RunStop")
    replace_once(service, "            run_id = self.run_id = uuid4()\n",
                 """            run_id = self.run_id = uuid4()
            control = conversation.paperbench_run_stop = RunStop()
""")
    replace_once(service, '                    self._log_run_phase("execution_exited", run_id)',
                 """                    await loop.run_in_executor(None, control.cleanup)
                    if control.cleanup_error:
                        self._log_run_phase("terminal_cleanup_failed", run_id)
                    self._log_run_phase("execution_exited", run_id)""")
    replace_once(service, "            async def apply_pause():",
                 """            self._conversation.paperbench_run_stop.requested.set()

            async def apply_pause():""")

    models = server / "models.py"
    replace_once(models, "    run_id: UUID | None = None\n    run_in_progress: bool | None = Field(",
                 "    run_id: UUID | None = None\n"
                 "    terminal_cleanup_failed: bool = False\n"
                 "    run_in_progress: bool | None = Field(")
    info = server / "conversation_service.py"
    replace_once(info, "        info.run_id = event_service.run_id\n",
                 """        info.run_id = event_service.run_id
        control = getattr(event_service.get_conversation(), "paperbench_run_stop", None)
        info.terminal_cleanup_failed = bool(control and control.cleanup_error)
""")
    runtime = stage / "source/core/experiment_runtime.py"
    replace_once(runtime, '                        if snapshot.get("run_id") != run_id:',
                 '''                        if snapshot.get("terminal_cleanup_failed"):
                            raise RemoteWorkerStopError("terminal_cleanup_failed", status)
                        if snapshot.get("run_id") != run_id:''')
    replace_once(runtime, '            run_id = snapshot.get("run_id")',
                 '''            if snapshot.get("terminal_cleanup_failed"):
                raise RemoteWorkerStopError("terminal_cleanup_failed", status)
            run_id = snapshot.get("run_id")''')

    tmux = terminals / "terminal/tmux_terminal.py"
    replace_once(tmux, "    def interrupt(self) -> bool:",
                 '''    def paperbench_shell_pid(self) -> int:
        return int(self.pane.pane_pid)

    def interrupt(self) -> bool:''')
    subprocess = terminals / "terminal/subprocess_terminal.py"
    replace_once(subprocess, "    def interrupt(self) -> bool:",
                 '''    def paperbench_shell_pid(self) -> int:
        return self.process.pid

    def interrupt(self) -> bool:''')
    session = terminals / "terminal/terminal_session.py"
    replace_once(session, "    def execute(self, action: TerminalAction) -> TerminalObservation:",
                 '''    def execute(self, action: TerminalAction, *, run_stop=None) -> TerminalObservation:''')
    replace_once(session, "        # Get initial state before sending command\n",
                 """        cleanup = run_stop.terminal(self.terminal) if run_stop is not None else None

        def stop_command():
            try:
                self.terminal.send_keys("C-C", enter=False)
                cleanup.stop()
                deadline = time.monotonic() + 2.0
                while not self.terminal.read_screen().rstrip().endswith(
                    CMD_OUTPUT_PS1_END.rstrip()
                ):
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Terminal did not return to its shell prompt")
                    time.sleep(0.05)
            except Exception as error:
                run_stop.cleanup_error = str(error)
                raise
            self.prev_status = TerminalCommandStatus.INTERRUPTED
            return TerminalObservation.from_text(
                text="Terminal command interrupted because the worker was paused.",
                command=command,
                is_error=True,
            )

        if run_stop is not None and run_stop.requested.is_set():
            return stop_command()

        # Get initial state before sending command
""")
    replace_once(session, "        while True:\n            _start_time = time.time()",
                 """        next_probe = 0.0
        while True:
            if run_stop is not None:
                if run_stop.requested.is_set():
                    return stop_command()
                now = time.monotonic()
                if now >= next_probe:
                    cleanup.observe()
                    next_probe = now + 2.0
            _start_time = time.time()""")

    tool = terminals / "impl.py"
    replace_once(tool, "                timeout=action.timeout,\n            )\n        )",
                 '''                timeout=action.timeout,
            ),
            run_stop=getattr(conversation, "paperbench_run_stop", None),
        )''')
    for before, after in (
        ("session.execute(command_action)", "session.execute(command_action, run_stop=run_stop)"),
        ("self.session.execute(action)", "self.session.execute(action, run_stop=run_stop)"),
        ("session.execute(cmd_action)", "session.execute(cmd_action, run_stop=run_stop)"),
    ):
        replace_once(tool, before, after)
    for marker in ("        if action.reset or self.session._closed:",
                   "        checkout_timeout = ("):
        replace_once(tool, marker,
                     '        run_stop = getattr(conversation, "paperbench_run_stop", None)\n' + marker)
    replace_once(tool, "        with self._pool.pane(timeout=checkout_timeout) as handle:",
                 """        stop_requested = run_stop.requested if run_stop is not None else None
        with self._pool.pane(
            timeout=checkout_timeout, stop_requested=stop_requested
        ) as handle:""")
    replace_once(tool, "        if action.reset and action.is_input:",
                 """        run_stop = getattr(conversation, "paperbench_run_stop", None)
        if run_stop is not None and run_stop.requested.is_set():
            return TerminalObservation.from_text(
                text="Terminal command skipped because the worker was paused.",
                command=action.command,
                is_error=True,
            )
        if action.reset and action.is_input:""")

    pane_pool = terminals / "terminal/tmux_pane_pool.py"
    replace_once(pane_pool, "    def pane(self, timeout: float | None = None) -> Iterator[PaneHandle]:",
                 """    def pane(
        self, timeout: float | None = None, *, stop_requested=None
    ) -> Iterator[PaneHandle]:""")
    replace_once(pane_pool, "        handle = PaneHandle(self.checkout(timeout=timeout))",
                 """        if stop_requested is None:
            terminal = self.checkout(timeout=timeout)
        else:
            deadline = None if timeout is None else time.monotonic() + timeout
            while not stop_requested.is_set():
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    raise TimeoutError("Terminal pane checkout expired")
                try:
                    terminal = self.checkout(timeout=0.25 if remaining is None
                                             else min(0.25, remaining))
                    break
                except TimeoutError:
                    continue
            else:
                raise RuntimeError("Terminal pane checkout interrupted by worker pause")
        handle = PaneHandle(terminal)""")


if __name__ == "__main__":
    install(Path(sys.argv[1]))
