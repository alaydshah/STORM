"""Install the generation-scoped pause handshake in an isolated DCCS checkout."""

from pathlib import Path
import sys

from install_harness import replace_once


def install(stage):
    sdk = stage / "software-agent-sdk"
    server = sdk / "openhands-agent-server/openhands/agent_server"
    service = server / "event_service.py"
    replace_once(service, "from datetime import datetime", "from datetime import datetime, timezone")
    replace_once(service, "from uuid import UUID", "from uuid import UUID, uuid4")
    replace_once(
        service,
        "    _run_task: asyncio.Task | None = field(default=None, init=False)",
        """    _run_task: asyncio.Task | None = field(default=None, init=False)
    run_id: UUID | None = field(default=None, init=False)
    _guarded_pause_task: asyncio.Task | None = field(default=None, init=False)

    @property
    def run_in_progress(self):
        return any(
            task is not None and not task.done()
            for task in (self._run_task, self._guarded_pause_task)
        )

    def _log_run_phase(self, phase, run_id):
        print(
            f"WORKER_STOP phase={phase} conversation={self.stored.id} run_id={run_id} "
            f"utc={datetime.now(timezone.utc).isoformat()}", flush=True,
        )""",
    )
    replace_once(
        service,
        "            if self._run_task is not None and not self._run_task.done():",
        "            if self.run_in_progress:",
    )
    replace_once(
        service,
        "            async def _run_and_publish():",
        """            run_id = self.run_id = uuid4()
            self._log_run_phase("run_started", run_id)

            async def _run_and_publish():""",
    )
    replace_once(
        service,
        "                finally:\n                    # Wait for all pending events",
        '                finally:\n                    self._log_run_phase("execution_exited", run_id)\n'
        "                    # Wait for all pending events",
    )
    replace_once(
        service,
        "                    # Clear task reference and publish state update\n"
        "                    self._run_task = None\n"
        "                    await self._publish_state_update()",
        """                    await self._publish_state_update()
                    self._log_run_phase("final_state_published", run_id)""",
    )
    replace_once(
        service,
        "    async def pause(self):",
        """    async def request_guarded_pause(self, run_id: UUID) -> str:
        async with self._run_lock:
            self._log_run_phase("pause_received", run_id)
            if run_id != self.run_id:
                self._log_run_phase("stale_pause_ignored", run_id)
                return "stale"
            if self._guarded_pause_task and not self._guarded_pause_task.done():
                return "accepted"
            if self._run_task is None or self._run_task.done():
                self._log_run_phase("pause_already_drained", run_id)
                return "drained"

            async def apply_pause():
                try:
                    self._log_run_phase("pause_dispatched", run_id)
                    await self.pause()
                    self._log_run_phase("pause_state_published", run_id)
                except Exception:
                    logger.exception("Guarded pause failed for run %s", run_id)
                    self._log_run_phase("pause_failed", run_id)

            # Admission for the next run stays closed until this task finishes.
            self._guarded_pause_task = asyncio.create_task(apply_pause())
            self._log_run_phase("pause_accepted", run_id)
            return "accepted"

    async def pause(self):""",
    )
    replace_once(
        server / "models.py",
        "    run_in_progress: bool | None = Field(",
        "    run_id: UUID | None = None\n    run_in_progress: bool | None = Field(",
    )
    replace_once(
        server / "models.py",
        "class RunConversationResponse(Success):",
        "class RunConversationResponse(Success):\n    run_id: UUID | None = None",
    )
    replace_once(
        server / "conversation_service.py",
        "        state = await event_service.get_state()\n"
        "        info = _compose_conversation_info_v1(event_service.stored, state)\n"
        "        task = event_service._run_task\n"
        "        info.run_in_progress = task is not None and not task.done()",
        """        observed_run = event_service.run_id
        was_running = event_service.run_in_progress
        state = await event_service.get_state()
        info = _compose_conversation_info_v1(event_service.stored, state)
        info.run_id = event_service.run_id
        info.run_in_progress = (
            was_running or event_service.run_in_progress or observed_run != info.run_id
        )""",
    )
    replace_once(
        server / "conversation_router.py",
        '@conversation_router.delete(\n    "/{conversation_id}",',
        """@conversation_router.post("/{conversation_id}/pause-run", status_code=202)
async def pause_run(
    conversation_id: UUID,
    run_id: UUID,
    conversation_service: ConversationService = Depends(get_conversation_service),
) -> dict[str, str]:
    event_service = await conversation_service.get_event_service(conversation_id)
    if event_service is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return {"status": await event_service.request_guarded_pause(run_id)}


@conversation_router.delete(
    "/{conversation_id}",""",
    )
    replace_once(
        server / "conversation_router.py",
        "    return RunConversationResponse(max_iterations=max_iterations)",
        "    return RunConversationResponse(max_iterations=max_iterations, run_id=event_service.run_id)",
    )
    client = sdk / "openhands-sdk/openhands/sdk/conversation/impl/remote_conversation.py"
    replace_once(
        client,
        "    def pause(self) -> None:",
        """    def request_pause_for_run(self, run_id: str) -> str:
        response = _send_request(
            self._client, "POST",
            f"{self._conversation_action_base_path}/{self._id}/pause-run",
            params={"run_id": run_id}, timeout=5,
        )
        return response.json()["status"]

    def pause(self) -> None:""",
    )
    replace_once(
        client,
        "                acknowledgement = resp.json()",
        """                acknowledgement = resp.json()
                if os.getenv("STORM_VALIDATE_GUARDED_PAUSE") == "1":
                    current_run = acknowledgement.get("run_id")
                    if not current_run:
                        raise RuntimeError("Guarded pause validation requires run IDs")
                    previous_run = getattr(self, "_validation_previous_run", None)
                    if previous_run is not None:
                        if self.request_pause_for_run(previous_run) != "stale":
                            raise RuntimeError("Server accepted a pause from a previous run")
                        print(
                            f"WORKER_STOP phase=stale_probe_passed old_run={previous_run} "
                            f"new_run={current_run} conversation={self._id}", flush=True)
                    self._validation_previous_run = current_run""",
    )
    runtime = stage / "source/core/experiment_runtime.py"
    replace_once(
        runtime,
        '''            raw_status, in_progress = bounded_call(
                "initial_status", read_status, time.monotonic() + min(5, timeout / 4))''',
        '''            snapshot = bounded_call(
                "initial_status", conversation.state.refresh_from_server,
                time.monotonic() + min(5, timeout / 4))
            raw_status, in_progress = snapshot.get("execution_status"), snapshot.get("run_in_progress")''',
    )
    replace_once(
        runtime,
        '''            if status in terminal and in_progress is False:
                return confirm_stopped()
    try:''',
        '''            run_id = snapshot.get("run_id")
            if run_id and callable(getattr(conversation, "request_pause_for_run", None)):
                status = str(snapshot.get("execution_status")).lower()
                if status not in terminal or snapshot.get("run_in_progress") is not False:
                    try:
                        ack = bounded_call(
                            "pause_enqueue", lambda: conversation.request_pause_for_run(run_id),
                            min(deadline, time.monotonic() + 8))
                        if ack == "stale":
                            raise RemoteWorkerStopError("run_changed", status)
                    except RemoteWorkerStopError as error:
                        if error.phase == "run_changed":
                            raise
                        # An ambiguous acknowledgement is safe to resolve using
                        # the independent status endpoint for this exact run.
                    while time.monotonic() < deadline:
                        snapshot = bounded_call(
                            "stop_confirmation", conversation.state.refresh_from_server, deadline)
                        if snapshot.get("run_id") != run_id:
                            raise RemoteWorkerStopError("run_changed", status)
                        status = str(snapshot.get("execution_status")).lower()
                        if status in terminal and snapshot.get("run_in_progress") is False:
                            break
                        time.sleep(min(0.2, max(0, deadline - time.monotonic())))
                    else:
                        raise RemoteWorkerStopError("run_drain", status)
                print(f"WORKER_STOP phase=controller_confirmed run_id={run_id} status={status}", flush=True)
                return confirm_stopped()
            if status in terminal and in_progress is False:
                return confirm_stopped()
    try:''',
    )


if __name__ == "__main__":
    install(Path(sys.argv[1]))
